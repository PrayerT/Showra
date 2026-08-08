"""Temporal workflow that coordinates bounded, typed PydanticAI agent work."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from pydantic_ai import AgentRunResult
from pydantic_ai.durable_exec.temporal import PydanticAIWorkflow
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

from .activity_names import (
    PERSIST_AGENT_ARTIFACT_ACTIVITY,
    RECORD_TEAM_EVENT_ACTIVITY,
    SIMULATE_DELIVERY_ACTIVITY,
)
from .agents import (
    TEAM_AGENTS,
    growth_lead,
    market_researcher,
    portfolio_strategist,
    risk_reviewer,
)
from .contracts import (
    AgentArtifact,
    AgentRole,
    DeliveryCommand,
    DeliveryKind,
    DeliveryReceipt,
    EventType,
    ExecutionMode,
    GrowthDecision,
    Handoff,
    TeamEvent,
    TeamRunInput,
    TeamRunResult,
    TeamSnapshot,
    TeamStatus,
    UsageRecord,
)

TEAM_TASK_QUEUE = "showra-growth-agent-sandbox-v1"

ACTIVITY_RETRY_POLICY = RetryPolicy(
    initial_interval=timedelta(milliseconds=10),
    backoff_coefficient=1.0,
    maximum_interval=timedelta(milliseconds=10),
    maximum_attempts=3,
    non_retryable_error_types=["SandboxExecutionModeError"],
)


@workflow.defn(name="showra-growth-company-team-sandbox-v1")
class CompanyGrowthTeamWorkflow(PydanticAIWorkflow):
    """One bounded operating cycle for a durable company growth team."""

    __pydantic_ai_agents__ = TEAM_AGENTS

    def __init__(self) -> None:
        self._organization_id: str | None = None
        self._scenario_id: str | None = None
        self._status = TeamStatus.CREATED
        self._artifacts: list[AgentArtifact] = []
        self._events: list[TeamEvent] = []
        self._seen_event_ids: set[str] = set()
        self._duplicate_event_count = 0
        self._rejected_event_count = 0
        self._deliveries: list[DeliveryReceipt] = []

    @workflow.query(name="snapshot")
    def snapshot(self) -> TeamSnapshot:
        return TeamSnapshot(
            organization_id=self._organization_id,
            scenario_id=self._scenario_id,
            status=self._status,
            artifact_count=len(self._artifacts),
            accepted_event_count=len(self._events),
            duplicate_event_count=self._duplicate_event_count,
            rejected_event_count=self._rejected_event_count,
            delivery_count=len(self._deliveries),
        )

    @workflow.signal(name="submit_event")
    async def submit_event(self, event: TeamEvent) -> None:
        if event.organization_id != self._organization_id or event.scenario_id != self._scenario_id:
            self._rejected_event_count += 1
            return
        if event.event_id in self._seen_event_ids:
            self._duplicate_event_count += 1
            return
        self._seen_event_ids.add(event.event_id)
        self._events.append(event)

    @workflow.run
    async def run(self, run_input: TeamRunInput) -> TeamRunResult:
        if run_input.execution_mode != ExecutionMode.DRY_RUN:
            raise ApplicationError(
                "sandbox workflow can only run in DRY_RUN mode",
                type="SandboxExecutionModeRejected",
                non_retryable=True,
            )

        self._organization_id = run_input.organization_id
        self._scenario_id = run_input.scenario_id

        self._status = TeamStatus.SCANNING_PORTFOLIO
        hypothesis_result = await portfolio_strategist.run(
            "\n".join(
                [
                    f"organization_id={run_input.organization_id}",
                    f"target_region={run_input.target_region}",
                    "products=",
                    *(product.model_dump_json() for product in run_input.products),
                ]
            )
        )
        hypothesis_artifact = await self._persist_agent_result(
            AgentRole.PORTFOLIO_STRATEGIST,
            hypothesis_result,
            source_artifact_ids=[],
        )

        self._status = TeamStatus.RESEARCHING_MARKET
        research_result = await market_researcher.run(
            "研究以下产品市场假设，并验证直接客户层级：\n"
            f"{hypothesis_result.output.model_dump_json()}"
        )
        research_artifact = await self._persist_agent_result(
            AgentRole.MARKET_RESEARCHER,
            research_result,
            source_artifact_ids=[hypothesis_artifact.artifact_id],
        )

        self._status = TeamStatus.REVIEWING_RISK
        review_result = await risk_reviewer.run(
            "审查以下假设与市场研究，只能批准 DRY_RUN：\n"
            f"hypothesis={hypothesis_result.output.model_dump_json()}\n"
            f"research={research_result.output.model_dump_json()}"
        )
        review_artifact = await self._persist_agent_result(
            AgentRole.RISK_REVIEWER,
            review_result,
            source_artifact_ids=[
                hypothesis_artifact.artifact_id,
                research_artifact.artifact_id,
            ],
        )

        if review_result.output.decision != "ALLOW_DRY_RUN":
            self._status = TeamStatus.BLOCKED
            decision = GrowthDecision(
                action="BLOCK",
                selected_product_id=hypothesis_result.output.product_id,
                selected_account_id="",
                rationale="RiskReviewer did not allow the dry-run.",
                requires_human=True,
            )
            return self._result(run_input, decision)

        self._status = TeamStatus.DECIDING
        lead_result = await growth_lead.run(
            "根据三个有来源的结构化产物做一次受控决策：\n"
            f"hypothesis={hypothesis_result.output.model_dump_json()}\n"
            f"research={research_result.output.model_dump_json()}\n"
            f"risk_review={review_result.output.model_dump_json()}"
        )
        decision_artifact = await self._persist_agent_result(
            AgentRole.GROWTH_LEAD,
            lead_result,
            source_artifact_ids=[
                hypothesis_artifact.artifact_id,
                research_artifact.artifact_id,
                review_artifact.artifact_id,
            ],
        )

        account = next(
            (
                account
                for account in research_result.output.accounts
                if account.account_id == lead_result.output.selected_account_id
            ),
            None,
        )
        account_already_contacted = (
            account is not None and account.account_id in run_input.suppressed_account_ids
        )
        if (
            lead_result.output.action != "RUN_ONE_ACCOUNT_DRY_RUN"
            or lead_result.output.requires_human
            or lead_result.output.selected_product_id != hypothesis_result.output.product_id
            or account is None
            or account_already_contacted
        ):
            self._status = TeamStatus.BLOCKED
            if account_already_contacted:
                blocked_rationale = (
                    "Deterministic cross-cycle suppression rejected an already contacted account."
                )
            else:
                blocked_rationale = "Deterministic guard rejected the GrowthLead recommendation."
            blocked_decision = lead_result.output.model_copy(
                update={
                    "action": "BLOCK",
                    "selected_account_id": (
                        lead_result.output.selected_account_id if account is not None else ""
                    ),
                    "rationale": blocked_rationale,
                    "requires_human": True,
                }
            )
            return self._result(run_input, blocked_decision)

        self._status = TeamStatus.DELIVERING
        initial_command = DeliveryCommand(
            organization_id=run_input.organization_id,
            scenario_id=run_input.scenario_id,
            execution_mode=run_input.execution_mode,
            idempotency_key=(
                f"{run_input.scenario_id}:{account.account_id}:initial:{decision_artifact.artifact_id}"
            ),
            account_id=account.account_id,
            delivery_kind=DeliveryKind.INITIAL,
            public_channel=account.public_channel,
            fail_after_commit_once=run_input.fail_initial_delivery_after_commit_once,
        )
        initial_receipt = await self._deliver(initial_command)
        self._deliveries.append(initial_receipt)
        if run_input.duplicate_initial_delivery_attempt:
            await self._deliver(initial_command)

        self._status = TeamStatus.WAITING_FOR_ENGAGEMENT
        try:
            await workflow.wait_condition(
                lambda: bool(self._events),
                timeout=timedelta(seconds=run_input.followup_delay_seconds),
                timeout_summary="wait for simulated customer engagement",
            )
        except TimeoutError:
            followup_receipt = await self._deliver(
                DeliveryCommand(
                    organization_id=run_input.organization_id,
                    scenario_id=run_input.scenario_id,
                    execution_mode=run_input.execution_mode,
                    idempotency_key=(f"{run_input.scenario_id}:{account.account_id}:followup:v1"),
                    account_id=account.account_id,
                    delivery_kind=DeliveryKind.FOLLOWUP,
                    public_channel=account.public_channel,
                )
            )
            self._deliveries.append(followup_receipt)
            self._status = TeamStatus.FOLLOWED_UP
            return self._result(run_input, lead_result.output)

        event = self._events[0]
        await workflow.execute_activity(
            RECORD_TEAM_EVENT_ACTIVITY,
            event,
            result_type=bool,
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=ACTIVITY_RETRY_POLICY,
        )
        if event.event_type == EventType.INQUIRY_SUBMITTED:
            self._status = TeamStatus.HANDOFF
            return self._result(
                run_input,
                lead_result.output,
                handoff=Handoff(
                    account_id=event.account_id,
                    reason="客户提交询价，停止自动流程并转人工。",
                    source_event_id=event.event_id,
                ),
            )
        if event.event_type == EventType.UNSUBSCRIBED:
            self._status = TeamStatus.BLOCKED
            return self._result(run_input, lead_result.output)

        self._status = TeamStatus.FOLLOWED_UP
        return self._result(run_input, lead_result.output)

    async def _persist_agent_result(
        self,
        role: AgentRole,
        result: AgentRunResult[Any],
        *,
        source_artifact_ids: list[str],
    ) -> AgentArtifact:
        usage = result.usage
        artifact = AgentArtifact(
            artifact_id=f"{self._scenario_id}:{role.value.lower()}:v1",
            organization_id=self._organization_id or "",
            scenario_id=self._scenario_id or "",
            role=role,
            source_artifact_ids=source_artifact_ids,
            payload=result.output.model_dump(mode="json"),
            usage=UsageRecord(
                requests=usage.requests,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            ),
        )
        await workflow.execute_activity(
            PERSIST_AGENT_ARTIFACT_ACTIVITY,
            artifact,
            result_type=bool,
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=ACTIVITY_RETRY_POLICY,
        )
        self._artifacts.append(artifact)
        return artifact

    async def _deliver(self, command: DeliveryCommand) -> DeliveryReceipt:
        receipt = await workflow.execute_activity(
            SIMULATE_DELIVERY_ACTIVITY,
            command,
            result_type=DeliveryReceipt,
            start_to_close_timeout=timedelta(seconds=10),
            retry_policy=ACTIVITY_RETRY_POLICY,
        )
        if (
            not receipt.simulation
            or receipt.provider != "simulation-channel-v1"
            or receipt.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "sandbox activity returned a non-simulation delivery receipt",
                type="SandboxProviderBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    def _result(
        self,
        run_input: TeamRunInput,
        decision: GrowthDecision,
        *,
        handoff: Handoff | None = None,
    ) -> TeamRunResult:
        return TeamRunResult(
            organization_id=run_input.organization_id,
            scenario_id=run_input.scenario_id,
            execution_mode=run_input.execution_mode,
            final_status=self._status,
            artifacts=self._artifacts,
            accepted_event_ids=[event.event_id for event in self._events],
            deliveries=self._deliveries,
            decision=decision,
            handoff=handoff,
        )
