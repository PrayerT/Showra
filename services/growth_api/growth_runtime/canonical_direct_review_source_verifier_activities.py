"""Temporal Activities for the receipt-bound direct-review SourceVerifier."""

from __future__ import annotations

import uuid
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .canonical_direct_review_source_verifier_names import (
    FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1,
    LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1,
    PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1,
)
from .canonical_direct_review_source_verifier_runtime_contracts import (
    CanonicalDirectReviewAgentInputV1,
    CanonicalDirectReviewFailureReceiptV1,
    CanonicalDirectReviewFailureRequestV1,
    CanonicalDirectReviewFinalizeReceiptV1,
    CanonicalDirectReviewFinalizeRequestV1,
    CanonicalDirectReviewProposalReceiptV1,
    CanonicalDirectReviewProposalWriteV1,
    CanonicalDirectReviewSourceVerifierRunInputV1,
    canonical_direct_review_runtime_hash_v1,
)


class CanonicalDirectReviewRuntimePortV1(Protocol):
    async def load_agent_input(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> CanonicalDirectReviewAgentInputV1: ...

    async def persist_proposal(
        self,
        write: CanonicalDirectReviewProposalWriteV1,
    ) -> CanonicalDirectReviewProposalReceiptV1: ...

    async def finalize_run(
        self,
        request: CanonicalDirectReviewFinalizeRequestV1,
    ) -> CanonicalDirectReviewFinalizeReceiptV1: ...

    async def fail_run(
        self,
        request: CanonicalDirectReviewFailureRequestV1,
    ) -> CanonicalDirectReviewFailureReceiptV1: ...


class CanonicalDirectReviewRuntimeActivitiesV1:
    def __init__(self, port: CanonicalDirectReviewRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=LOAD_CANONICAL_DIRECT_REVIEW_AGENT_INPUT_ACTIVITY_V1)
    async def load_agent_input(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> CanonicalDirectReviewAgentInputV1:
        result = await self._port.load_agent_input(run_input)
        if (
            result.organization_id != run_input.organization_id
            or result.team_run_id != run_input.team_run_id
            or result.source_verifier_work_item_ref != run_input.source_verifier_work_item_ref
            or result.candidate_observation_ref != run_input.candidate_observation_ref
            or result.search_run_ref != run_input.search_run_ref
            or result.evidence_index_ref != run_input.evidence_index_ref
            or result.evidence_index_hash != run_input.evidence_index_hash
            or result.prompt_bundle_version != run_input.prompt_bundle_version
            or result.model_bundle_version != run_input.model_bundle_version
            or result.raw_document_count
            or result.contact_record_count
            or result.qualification_grant_count
            or result.provider_call_count
            or result.external_side_effect_count
        ):
            raise ApplicationError(
                "direct-review Agent input crossed the prepared exact scope",
                type="CanonicalDirectReviewAgentInputBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=PERSIST_CANONICAL_DIRECT_REVIEW_PROPOSAL_ACTIVITY_V1)
    async def persist_proposal(
        self,
        write: CanonicalDirectReviewProposalWriteV1,
    ) -> CanonicalDirectReviewProposalReceiptV1:
        receipt = await self._port.persist_proposal(write)
        run = write.run_input
        if (
            receipt.organization_id != run.organization_id
            or receipt.team_run_id != run.team_run_id
            or receipt.source_verifier_work_item_ref != run.source_verifier_work_item_ref
            or receipt.candidate_observation_ref != run.candidate_observation_ref
            or receipt.write_hash != write.write_hash
            or not receipt.proposal_recorded
            or receipt.qualification_grant_count
            or receipt.buyer_signal_grant_count
            or receipt.page_grant_count
            or receipt.interaction_grant_count
            or receipt.delivery_grant_count
            or receipt.provider_call_count
            or receipt.provider_send_count
            or receipt.customer_side_effect_count
        ):
            raise ApplicationError(
                "direct-review proposal receipt crossed the proposal-only boundary",
                type="CanonicalDirectReviewProposalBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=FINALIZE_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1)
    async def finalize_run(
        self,
        request: CanonicalDirectReviewFinalizeRequestV1,
    ) -> CanonicalDirectReviewFinalizeReceiptV1:
        receipt = await self._port.finalize_run(request)
        if (
            receipt.organization_id != request.result.run_input.organization_id
            or receipt.team_run_id != request.result.run_input.team_run_id
            or receipt.result_hash != request.result_hash
            or receipt.status != "COMPLETED"
            or receipt.provider_call_count
            or receipt.provider_send_count
            or receipt.customer_side_effect_count
        ):
            raise ApplicationError(
                "direct-review finalization receipt crossed the run boundary",
                type="CanonicalDirectReviewFinalizationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=FAIL_CANONICAL_DIRECT_REVIEW_RUN_ACTIVITY_V1)
    async def fail_run(
        self,
        request: CanonicalDirectReviewFailureRequestV1,
    ) -> CanonicalDirectReviewFailureReceiptV1:
        receipt = await self._port.fail_run(request)
        if (
            receipt.organization_id != request.run_input.organization_id
            or receipt.team_run_id != request.run_input.team_run_id
            or receipt.source_verifier_work_item_ref
            != request.run_input.source_verifier_work_item_ref
            or receipt.stage != request.stage
            or receipt.error_code != request.error_code
            or receipt.failure_hash != request.failure_hash
            or receipt.status != request.terminal_status
            or receipt.provider_call_count
            or receipt.provider_send_count
            or receipt.customer_side_effect_count
        ):
            raise ApplicationError(
                "direct-review failure receipt crossed the run boundary",
                type="CanonicalDirectReviewFailureBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (
            self.load_agent_input,
            self.persist_proposal,
            self.finalize_run,
            self.fail_run,
        )


class InMemoryCanonicalDirectReviewRuntimePortV1:
    """Idempotent zero-provider adapter used by workflow/replay tests."""

    def __init__(self, *, agent_inputs: tuple[CanonicalDirectReviewAgentInputV1, ...]) -> None:
        self._inputs = {item.evidence_index_ref: item for item in agent_inputs}
        if len(self._inputs) != len(agent_inputs):
            raise ValueError("direct-review evidence index refs must be unique")
        self.load_calls: list[CanonicalDirectReviewSourceVerifierRunInputV1] = []
        self.proposal_writes: list[CanonicalDirectReviewProposalWriteV1] = []
        self.finalize_calls: list[CanonicalDirectReviewFinalizeRequestV1] = []
        self.failure_calls: list[CanonicalDirectReviewFailureRequestV1] = []
        self._proposal_receipts: dict[str, CanonicalDirectReviewProposalReceiptV1] = {}
        self._final_receipts: dict[str, CanonicalDirectReviewFinalizeReceiptV1] = {}
        self._failure_receipts: dict[str, CanonicalDirectReviewFailureReceiptV1] = {}
        self.provider_call_count = 0
        self.provider_send_count = 0
        self.customer_side_effect_count = 0

    async def load_agent_input(
        self,
        run_input: CanonicalDirectReviewSourceVerifierRunInputV1,
    ) -> CanonicalDirectReviewAgentInputV1:
        self.load_calls.append(run_input)
        try:
            return self._inputs[run_input.evidence_index_ref]
        except KeyError as exc:
            raise RuntimeError("committed direct-review Agent input is unavailable") from exc

    async def persist_proposal(
        self,
        write: CanonicalDirectReviewProposalWriteV1,
    ) -> CanonicalDirectReviewProposalReceiptV1:
        self.proposal_writes.append(write)
        existing = self._proposal_receipts.get(write.idempotency_key)
        if existing is not None:
            if existing.write_hash != write.write_hash:
                raise RuntimeError("proposal idempotency key was reused with drift")
            return existing.model_copy(update={"replayed": True})
        artifact_id = uuid.uuid5(uuid.NAMESPACE_URL, f"artifact:{write.write_hash}")
        application_id = uuid.uuid5(uuid.NAMESPACE_URL, f"application:{write.write_hash}")
        artifact_hash = canonical_direct_review_runtime_hash_v1(
            {
                "agent_input": write.agent_input.model_dump(mode="json"),
                "semantic_decisions": write.semantic_decisions.model_dump(mode="json"),
            }
        )
        receipt = CanonicalDirectReviewProposalReceiptV1(
            organization_id=write.run_input.organization_id,
            team_run_id=write.run_input.team_run_id,
            source_verifier_work_item_ref=(write.run_input.source_verifier_work_item_ref),
            candidate_observation_ref=write.run_input.candidate_observation_ref,
            artifact_ref=f"agent-artifact:{artifact_id}",
            artifact_content_hash=artifact_hash,
            application_ref=f"artifact-application:{application_id}",
            application_hash=canonical_direct_review_runtime_hash_v1(
                {
                    "artifact_hash": artifact_hash,
                    "target": write.run_input.candidate_observation_ref,
                }
            ),
            write_hash=write.write_hash,
            replayed=False,
        )
        self._proposal_receipts[write.idempotency_key] = receipt
        return receipt

    async def finalize_run(
        self,
        request: CanonicalDirectReviewFinalizeRequestV1,
    ) -> CanonicalDirectReviewFinalizeReceiptV1:
        self.finalize_calls.append(request)
        existing = self._final_receipts.get(request.idempotency_key)
        if existing is not None:
            if existing.result_hash != request.result_hash:
                raise RuntimeError("finalization idempotency key was reused with drift")
            return existing
        receipt = CanonicalDirectReviewFinalizeReceiptV1(
            organization_id=request.result.run_input.organization_id,
            team_run_id=request.result.run_input.team_run_id,
            result_hash=request.result_hash,
        )
        self._final_receipts[request.idempotency_key] = receipt
        return receipt

    async def fail_run(
        self,
        request: CanonicalDirectReviewFailureRequestV1,
    ) -> CanonicalDirectReviewFailureReceiptV1:
        self.failure_calls.append(request)
        existing = self._failure_receipts.get(request.idempotency_key)
        if existing is not None:
            if existing.failure_hash != request.failure_hash:
                raise RuntimeError("failure idempotency key was reused with drift")
            return existing
        receipt = CanonicalDirectReviewFailureReceiptV1(
            organization_id=request.run_input.organization_id,
            team_run_id=request.run_input.team_run_id,
            source_verifier_work_item_ref=(request.run_input.source_verifier_work_item_ref),
            stage=request.stage,
            error_code=request.error_code,
            failure_hash=request.failure_hash,
            status=request.terminal_status,
        )
        self._failure_receipts[request.idempotency_key] = receipt
        return receipt


__all__ = [
    "CanonicalDirectReviewRuntimeActivitiesV1",
    "CanonicalDirectReviewRuntimePortV1",
    "InMemoryCanonicalDirectReviewRuntimePortV1",
]
