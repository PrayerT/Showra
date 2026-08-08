"""Temporal Activity boundary for the GrowthProgram Supervisor v2."""

from __future__ import annotations

import hashlib
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .journey_contracts import canonical_payload_hash
from .journey_contracts_v2 import ProgramJourneyRunInputV2
from .program_supervisor_contracts import (
    ProgramSupervisorCompletionReceiptV2,
    ProgramSupervisorCompletionRequestV2,
    ProgramSupervisorCyclePlanV2,
    ProgramSupervisorCycleRequestV2,
    ProgramSupervisorDisposition,
    ProgramSupervisorTriggerKind,
)
from .program_supervisor_names import (
    COMPLETE_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2,
    PLAN_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2,
)


def program_supervisor_completion_fingerprint(
    receipt: ProgramSupervisorCompletionReceiptV2,
) -> str:
    payload = receipt.model_dump(mode="json", exclude={"completion_fingerprint"})
    return f"sha256:{canonical_payload_hash(payload)}"


class ProgramSupervisorRuntimePortV2(Protocol):
    """PostgreSQL application seam used by the I/O-free Supervisor Workflow."""

    async def plan_cycle(
        self,
        request: ProgramSupervisorCycleRequestV2,
    ) -> ProgramSupervisorCyclePlanV2: ...

    async def complete_cycle(
        self,
        request: ProgramSupervisorCompletionRequestV2,
    ) -> ProgramSupervisorCompletionReceiptV2: ...


def _plan_scope_matches(
    request: ProgramSupervisorCycleRequestV2,
    plan: ProgramSupervisorCyclePlanV2,
) -> bool:
    return (
        plan.organization_id == request.organization_id
        and plan.team_id == request.team_id
        and plan.runtime_binding_id == request.runtime_binding_id
        and plan.program_ref == request.program_ref
        and plan.program_fingerprint == request.program_fingerprint
        and plan.trigger_ref == request.trigger.trigger_ref
        and plan.external_side_effect_count == 0
    )


def _run_input_matches_cycle(
    request: ProgramSupervisorCycleRequestV2,
    run_input: ProgramJourneyRunInputV2,
) -> bool:
    return (
        run_input.organization_id == request.organization_id
        and run_input.team_id == request.team_id
        and run_input.runtime_binding_id == request.runtime_binding_id
        and run_input.activation_epoch == request.activation_epoch
        and run_input.binding_generation == request.binding_generation
        and run_input.execution_mode == request.execution_mode
        and run_input.execution_profile == request.execution_profile
        and run_input.scenario_id == request.scenario_id
        and run_input.scenario_version == request.scenario_version
        and run_input.scenario_content_hash == request.scenario_content_hash
        and run_input.mandate_ref == request.mandate_ref
        and run_input.mandate_version == request.mandate_version
        and run_input.parent_kind == "GROWTH_PROGRAM"
        and run_input.parent_ref == request.program_ref
        and run_input.parent_fingerprint == request.program_fingerprint
    )


def _receipt_scope_matches(
    *,
    organization_id: str,
    team_id: str,
    runtime_binding_id: str,
    supervisor_workflow_id: str,
    program_ref: str,
    program_fingerprint: str,
    receipt: ProgramSupervisorCompletionReceiptV2,
) -> bool:
    return (
        receipt.organization_id == organization_id
        and receipt.team_id == team_id
        and receipt.runtime_binding_id == runtime_binding_id
        and receipt.supervisor_workflow_id == supervisor_workflow_id
        and receipt.program_ref == program_ref
        and receipt.program_fingerprint == program_fingerprint
        and receipt.external_side_effect_count == 0
        and receipt.completion_fingerprint == program_supervisor_completion_fingerprint(receipt)
    )


class ProgramSupervisorRuntimeActivitiesV2:
    def __init__(self, port: ProgramSupervisorRuntimePortV2) -> None:
        self._port = port

    @activity.defn(name=PLAN_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2)
    async def plan_cycle(
        self,
        request: ProgramSupervisorCycleRequestV2,
    ) -> ProgramSupervisorCyclePlanV2:
        plan = await self._port.plan_cycle(request)
        if not _plan_scope_matches(request, plan):
            raise ApplicationError(
                "Program Supervisor plan crossed its immutable runtime boundary",
                type="ProgramSupervisorPlanBoundaryViolated",
                non_retryable=True,
            )
        if plan.disposition is ProgramSupervisorDisposition.RUN_CHILD and (
            plan.run_input is None or not _run_input_matches_cycle(request, plan.run_input)
        ):
            raise ApplicationError(
                "Program Supervisor child input crossed its immutable runtime boundary",
                type="ProgramSupervisorChildBoundaryViolated",
                non_retryable=True,
            )
        receipt = plan.reconciliation_receipt
        if receipt is not None and (
            not _receipt_scope_matches(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                supervisor_workflow_id=request.supervisor_workflow_id,
                program_ref=request.program_ref,
                program_fingerprint=request.program_fingerprint,
                receipt=receipt,
            )
            or (
                request.last_team_run_id is not None
                and receipt.team_run_id != request.last_team_run_id
            )
            or (
                request.last_campaign_ref is not None
                and receipt.campaign_ref != request.last_campaign_ref
            )
            or (
                request.last_completion_fingerprint is not None
                and receipt.completion_fingerprint != request.last_completion_fingerprint
            )
        ):
            raise ApplicationError(
                "Program Supervisor reconciliation receipt crossed its completed-result fence",
                type="ProgramSupervisorReconciliationBoundaryViolated",
                non_retryable=True,
            )
        return plan

    @activity.defn(name=COMPLETE_PROGRAM_SUPERVISOR_CYCLE_ACTIVITY_V2)
    async def complete_cycle(
        self,
        request: ProgramSupervisorCompletionRequestV2,
    ) -> ProgramSupervisorCompletionReceiptV2:
        result = request.result
        if (
            result.organization_id != request.organization_id
            or result.team_id != request.team_id
            or result.runtime_binding_id != request.runtime_binding_id
            or result.parent_kind != "GROWTH_PROGRAM"
            or result.parent_ref != request.program_ref
            or result.parent_fingerprint != request.program_fingerprint
            or result.external_side_effect_count != 0
        ):
            raise ApplicationError(
                "Program child result crossed its immutable Supervisor boundary",
                type="ProgramSupervisorChildResultBoundaryViolated",
                non_retryable=True,
            )
        receipt = await self._port.complete_cycle(request)
        if (
            not _receipt_scope_matches(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                supervisor_workflow_id=request.supervisor_workflow_id,
                program_ref=request.program_ref,
                program_fingerprint=request.program_fingerprint,
                receipt=receipt,
            )
            or receipt.team_run_id != result.team_run_id
            or receipt.campaign_ref != result.campaign_ref
        ):
            raise ApplicationError(
                "Program completion receipt crossed its immutable Supervisor boundary",
                type="ProgramSupervisorCompletionBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.plan_cycle, self.complete_cycle)


class InMemoryOfflineReplayProgramSupervisorPortV2:
    """Idempotent, zero-side-effect Supervisor reference port for Replay tests."""

    def __init__(
        self,
        *,
        run_inputs: tuple[ProgramJourneyRunInputV2, ...] = (),
        next_wake_delay_seconds: int | None = 1,
    ) -> None:
        self._remaining_inputs = list(run_inputs)
        self._next_wake_delay_seconds = next_wake_delay_seconds
        self._plans: dict[
            str,
            tuple[ProgramSupervisorCycleRequestV2, ProgramSupervisorCyclePlanV2],
        ] = {}
        self._completion_requests: dict[str, ProgramSupervisorCompletionRequestV2] = {}
        self._completion_receipts: dict[str, ProgramSupervisorCompletionReceiptV2] = {}
        self.plan_requests: list[ProgramSupervisorCycleRequestV2] = []
        self.completion_requests: list[ProgramSupervisorCompletionRequestV2] = []
        self.external_side_effect_count = 0
        self.maximum_active_children = 0
        self._active_children = 0

    async def plan_cycle(
        self,
        request: ProgramSupervisorCycleRequestV2,
    ) -> ProgramSupervisorCyclePlanV2:
        existing = self._plans.get(request.trigger.trigger_ref)
        if existing is not None:
            original, plan = existing
            if original != request:
                raise RuntimeError("trigger reference was reused with different cycle input")
            return plan

        reconciliation = None
        if request.trigger.kind is ProgramSupervisorTriggerKind.RECONCILIATION:
            if request.last_team_run_id is None:
                raise RuntimeError("reconciliation requires a completed TeamRun reference")
            reconciliation = self._completion_receipts.get(request.last_team_run_id)
            if reconciliation is None:
                raise RuntimeError("completed result has no persisted completion receipt")
            plan = ProgramSupervisorCyclePlanV2(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                program_ref=request.program_ref,
                program_fingerprint=request.program_fingerprint,
                trigger_ref=request.trigger.trigger_ref,
                disposition=ProgramSupervisorDisposition.NOOP,
                reason_codes=("PROGRAM_COMPLETION_RECONCILED",),
                reconciliation_receipt=reconciliation,
                next_wake_delay_seconds=reconciliation.next_wake_delay_seconds,
            )
        elif self._remaining_inputs:
            run_input = self._remaining_inputs.pop(0)
            if not _run_input_matches_cycle(request, run_input):
                raise RuntimeError("planned child input does not match the Supervisor cycle")
            self._active_children += 1
            self.maximum_active_children = max(
                self.maximum_active_children,
                self._active_children,
            )
            plan = ProgramSupervisorCyclePlanV2(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                program_ref=request.program_ref,
                program_fingerprint=request.program_fingerprint,
                trigger_ref=request.trigger.trigger_ref,
                disposition=ProgramSupervisorDisposition.RUN_CHILD,
                reason_codes=("PROGRAM_CAMPAIGN_READY",),
                child_workflow_id=f"program-supervised-child:{run_input.team_run_id}",
                run_input=run_input,
            )
        else:
            plan = ProgramSupervisorCyclePlanV2(
                organization_id=request.organization_id,
                team_id=request.team_id,
                runtime_binding_id=request.runtime_binding_id,
                program_ref=request.program_ref,
                program_fingerprint=request.program_fingerprint,
                trigger_ref=request.trigger.trigger_ref,
                disposition=ProgramSupervisorDisposition.NOOP,
                reason_codes=("PROGRAM_NO_CAMPAIGN_READY",),
            )
        self.plan_requests.append(request)
        self._plans[request.trigger.trigger_ref] = (request, plan)
        return plan

    async def complete_cycle(
        self,
        request: ProgramSupervisorCompletionRequestV2,
    ) -> ProgramSupervisorCompletionReceiptV2:
        result = request.result
        existing = self._completion_receipts.get(result.team_run_id)
        if existing is not None:
            if self._completion_requests[result.team_run_id] != request:
                raise RuntimeError("TeamRun completion was replayed with a different result")
            return existing
        if not result.accepted or result.external_side_effect_count != 0:
            raise RuntimeError("only accepted zero-side-effect Program results may complete")

        memory_id = uuid5(
            NAMESPACE_URL,
            f"showra-growth-program-supervisor-memory:{result.parent_ref}:{result.team_run_id}",
        )
        source_plan = next(
            (
                plan
                for _, plan in self._plans.values()
                if plan.run_input is not None and plan.run_input.team_run_id == result.team_run_id
            ),
            None,
        )
        if source_plan is None or source_plan.run_input is None:
            raise RuntimeError("completion has no admitted Supervisor child plan")
        memory_version = source_plan.run_input.program_memory_version + 1
        memory_hash = f"sha256:{hashlib.sha256(result.model_dump_json().encode()).hexdigest()}"
        evaluation_digest = hashlib.sha256(
            ("evaluation:" + result.model_dump_json()).encode()
        ).hexdigest()
        evaluation_hash = f"sha256:{evaluation_digest}"
        values = {
            "organization_id": request.organization_id,
            "team_id": request.team_id,
            "runtime_binding_id": request.runtime_binding_id,
            "supervisor_workflow_id": request.supervisor_workflow_id,
            "program_ref": request.program_ref,
            "program_fingerprint": request.program_fingerprint,
            "team_run_id": result.team_run_id,
            "campaign_ref": result.campaign_ref,
            "campaign_status": "COMPLETED",
            "program_status": "RAMPING",
            "activation_decision": "KEEP_RAMPING",
            "evaluation_fingerprint": evaluation_hash,
            "program_memory_ref": f"memory-record:{memory_id}:v{memory_version}",
            "program_memory_content_hash": memory_hash,
            "program_memory_version": memory_version,
            "reason_codes": ("MINIMUM_COMPLETED_CAMPAIGNS_NOT_MET",),
            "next_wake_delay_seconds": self._next_wake_delay_seconds,
            "external_side_effect_count": 0,
        }
        provisional = ProgramSupervisorCompletionReceiptV2(
            **values,
            completion_fingerprint=f"sha256:{'0' * 64}",
        )
        receipt = provisional.model_copy(
            update={
                "completion_fingerprint": program_supervisor_completion_fingerprint(provisional)
            }
        )
        self._active_children -= 1
        self.completion_requests.append(request)
        self._completion_requests[result.team_run_id] = request
        self._completion_receipts[result.team_run_id] = receipt
        return receipt
