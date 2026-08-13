"""Activity boundary for the dedicated LIVE page-content lane.

The Workflow sees only typed, replay-stable DTOs.  All reads and writes are
delegated through this narrow port; no Search, SourceFetch, channel, or send
provider can be registered here.  A production Django/page adapter is wired
separately, while the in-memory implementation is strictly for regression.
"""

from __future__ import annotations

import hashlib
from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .live_page_content_contracts import ContentResearchInputV1
from .live_page_content_names import (
    FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1,
    PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1,
)
from .live_page_content_runtime_contracts import (
    LandingProposalApplicationReceiptV1,
    LandingProposalWriteV1,
    LivePageContentFailureReceiptV1,
    LivePageContentFailureRequestV1,
    LivePageContentFinalizeReceiptV1,
    LivePageContentFinalizeRequestV1,
    LivePageContentMaterializationReceiptV1,
    LivePageContentMaterializationRequestV1,
    LivePageContentRunInputV1,
    canonical_live_page_content_runtime_hash,
)


class LivePageContentRuntimePortV1(Protocol):
    async def load_content_research_input(
        self,
        run_input: LivePageContentRunInputV1,
    ) -> ContentResearchInputV1: ...

    async def persist_and_apply_landing_proposal(
        self,
        write: LandingProposalWriteV1,
    ) -> LandingProposalApplicationReceiptV1: ...

    async def materialize_live_page_content(
        self,
        request: LivePageContentMaterializationRequestV1,
    ) -> LivePageContentMaterializationReceiptV1: ...

    async def finalize_live_page_content_run(
        self,
        request: LivePageContentFinalizeRequestV1,
    ) -> LivePageContentFinalizeReceiptV1: ...

    async def fail_live_page_content_run(
        self,
        request: LivePageContentFailureRequestV1,
    ) -> LivePageContentFailureReceiptV1: ...


def _research_input_matches_run(
    run_input: LivePageContentRunInputV1,
    research_input: ContentResearchInputV1,
) -> bool:
    lineage = research_input.lineage
    return all(
        (
            lineage.organization_id == run_input.organization_id,
            lineage.team_run_id == run_input.team_run_id,
            lineage.work_item_ref == run_input.work_item_ref,
            lineage.mandate_ref == run_input.mandate_ref,
            lineage.mandate_content_hash == run_input.mandate_content_hash,
            lineage.subject_ref == run_input.journey_ref,
            lineage.subject_content_hash == run_input.journey_content_hash,
            lineage.prompt_bundle_version == run_input.prompt_bundle_version,
            lineage.model_bundle_version == run_input.model_bundle_version,
            lineage.toolset_version == run_input.toolset_version,
            lineage.policy_bundle_version == run_input.policy_bundle_version,
            research_input.journey_ref == run_input.journey_ref,
            research_input.journey_version == run_input.journey_version,
            research_input.journey_content_hash == run_input.journey_content_hash,
            research_input.qualification_snapshot_ref == run_input.qualification_snapshot_ref,
            research_input.qualification_snapshot_hash == run_input.qualification_snapshot_hash,
            research_input.catalog_product_ref == run_input.catalog_product_ref,
            research_input.product_snapshot_ref == run_input.product_snapshot_ref,
            research_input.product_snapshot_hash == run_input.product_snapshot_hash,
            research_input.promotion_assessment_ref == run_input.promotion_assessment_ref,
            research_input.promotion_assessment_hash == run_input.promotion_assessment_hash,
        )
    )


def _application_receipt_matches_write(
    write: LandingProposalWriteV1,
    receipt: LandingProposalApplicationReceiptV1,
) -> bool:
    run = write.run_input
    return all(
        (
            receipt.organization_id == run.organization_id,
            receipt.team_run_id == run.team_run_id,
            receipt.work_item_ref == run.work_item_ref,
            receipt.journey_ref == run.journey_ref,
            receipt.journey_version == run.journey_version,
            receipt.proposal_ref == write.proposal.proposal_ref,
            receipt.proposal_hash == write.proposal_hash,
            receipt.artifact_content_hash == write.proposal_hash,
            receipt.target_version == run.journey_version,
            receipt.proposal_only,
            receipt.domain_write_count == 0,
            receipt.page_publish_count == 0,
            receipt.provider_call_count == 0,
            receipt.provider_send_count == 0,
            receipt.customer_side_effect_count == 0,
            receipt.external_side_effect_count == 0,
        )
    )


def _materialization_receipt_matches_request(
    request: LivePageContentMaterializationRequestV1,
    receipt: LivePageContentMaterializationReceiptV1,
) -> bool:
    run = request.run_input
    return all(
        (
            receipt.organization_id == run.organization_id,
            receipt.team_run_id == run.team_run_id,
            receipt.journey_ref == run.journey_ref,
            receipt.journey_version == run.journey_version,
            receipt.proposal_hash == request.proposal_hash,
            receipt.application_ref == request.application_ref,
            receipt.application_content_hash == request.application_content_hash,
            receipt.expires_at == request.expires_at,
            receipt.private_access,
            not receipt.public_access,
            receipt.provider_call_count <= run.page_provider_call_limit,
            receipt.external_write_count <= 1,
            receipt.provider_send_count == 0,
            receipt.customer_side_effect_count == 0,
        )
    )


class LivePageContentRuntimeActivitiesV1:
    """Temporal Activities enforcing the ref/hash and zero-send fence."""

    def __init__(self, port: LivePageContentRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=LOAD_LIVE_PAGE_CONTENT_INPUT_ACTIVITY_V1)
    async def load_content_research_input(
        self,
        run_input: LivePageContentRunInputV1,
    ) -> ContentResearchInputV1:
        research_input = await self._port.load_content_research_input(run_input)
        if not _research_input_matches_run(run_input, research_input):
            raise ApplicationError(
                "Content research input crossed the frozen Journey or Catalog scope",
                type="LivePageContentInputBoundaryViolated",
                non_retryable=True,
            )
        return research_input

    @activity.defn(name=PERSIST_LIVE_PAGE_CONTENT_PROPOSAL_ACTIVITY_V1)
    async def persist_and_apply_landing_proposal(
        self,
        write: LandingProposalWriteV1,
    ) -> LandingProposalApplicationReceiptV1:
        receipt = await self._port.persist_and_apply_landing_proposal(write)
        if not _application_receipt_matches_write(write, receipt):
            raise ApplicationError(
                "Landing proposal application receipt crossed its immutable write",
                type="LivePageContentProposalApplicationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=MATERIALIZE_LIVE_PAGE_CONTENT_ACTIVITY_V1)
    async def materialize_live_page_content(
        self,
        request: LivePageContentMaterializationRequestV1,
    ) -> LivePageContentMaterializationReceiptV1:
        receipt = await self._port.materialize_live_page_content(request)
        if not _materialization_receipt_matches_request(request, receipt):
            raise ApplicationError(
                "Private page receipt crossed the frozen application scope",
                type="LivePageContentMaterializationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=FINALIZE_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1)
    async def finalize_live_page_content_run(
        self,
        request: LivePageContentFinalizeRequestV1,
    ) -> LivePageContentFinalizeReceiptV1:
        receipt = await self._port.finalize_live_page_content_run(request)
        result = request.result
        if (
            receipt.organization_id != result.run_input.organization_id
            or receipt.team_run_id != result.run_input.team_run_id
            or receipt.result_hash != request.result_hash
            or receipt.provider_call_count != result.provider_call_count
            or receipt.external_write_count != result.external_write_count
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "Finalized page-content receipt drifted from the immutable run result",
                type="LivePageContentFinalizationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @activity.defn(name=FAIL_LIVE_PAGE_CONTENT_RUN_ACTIVITY_V1)
    async def fail_live_page_content_run(
        self,
        request: LivePageContentFailureRequestV1,
    ) -> LivePageContentFailureReceiptV1:
        receipt = await self._port.fail_live_page_content_run(request)
        if (
            receipt.organization_id != request.run_input.organization_id
            or receipt.team_run_id != request.run_input.team_run_id
            or receipt.stage != request.stage
            or receipt.error_code != request.error_code
            or receipt.failure_hash != request.failure_hash
            or receipt.status != "FAILED"
            or receipt.provider_call_count > request.run_input.page_provider_call_limit
            or receipt.external_write_count > 1
            or receipt.provider_send_count != 0
            or receipt.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "Failed page-content receipt drifted from the immutable failure",
                type="LivePageContentFailureFinalizationBoundaryViolated",
                non_retryable=True,
            )
        return receipt

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (
            self.load_content_research_input,
            self.persist_and_apply_landing_proposal,
            self.materialize_live_page_content,
            self.finalize_live_page_content_run,
            self.fail_live_page_content_run,
        )


class InMemoryLivePageContentRuntimePortV1:
    """Idempotent zero-network adapter for workflow and replay regression."""

    def __init__(self, *, research_inputs: tuple[ContentResearchInputV1, ...]) -> None:
        self._research_inputs = {
            (item.lineage.organization_id, item.journey_ref, item.journey_version): item
            for item in research_inputs
        }
        if len(self._research_inputs) != len(research_inputs):
            raise ValueError("content research input scopes must be unique")
        self.load_calls: list[LivePageContentRunInputV1] = []
        self.proposal_writes: list[LandingProposalWriteV1] = []
        self.materialization_requests: list[LivePageContentMaterializationRequestV1] = []
        self.finalization_calls: list[LivePageContentFinalizeRequestV1] = []
        self.failure_calls: list[LivePageContentFailureRequestV1] = []
        self._applications: dict[
            str,
            tuple[LandingProposalWriteV1, LandingProposalApplicationReceiptV1],
        ] = {}
        self._pages: dict[
            str,
            tuple[
                LivePageContentMaterializationRequestV1,
                LivePageContentMaterializationReceiptV1,
            ],
        ] = {}
        self._finalized: dict[
            str,
            tuple[LivePageContentFinalizeRequestV1, LivePageContentFinalizeReceiptV1],
        ] = {}
        self._failures: dict[
            str,
            tuple[LivePageContentFailureRequestV1, LivePageContentFailureReceiptV1],
        ] = {}
        self.search_provider_call_count = 0
        self.channel_provider_call_count = 0
        self.provider_send_count = 0
        self.customer_side_effect_count = 0

    async def load_content_research_input(
        self,
        run_input: LivePageContentRunInputV1,
    ) -> ContentResearchInputV1:
        self.load_calls.append(run_input)
        key = (run_input.organization_id, run_input.journey_ref, run_input.journey_version)
        research_input = self._research_inputs.get(key)
        if research_input is None:
            raise RuntimeError("frozen ContentResearchInput is unavailable")
        return research_input

    async def persist_and_apply_landing_proposal(
        self,
        write: LandingProposalWriteV1,
    ) -> LandingProposalApplicationReceiptV1:
        self.proposal_writes.append(write)
        existing = self._applications.get(write.idempotency_key)
        if existing is not None:
            if existing[0] != write:
                raise RuntimeError("landing proposal idempotency key was reused with drift")
            return existing[1]

        digest = hashlib.sha256(
            f"{write.run_input.team_run_id}:{write.proposal_hash}".encode()
        ).hexdigest()[:32]
        artifact_ref = f"agent-artifact:{digest}"
        application_ref = f"artifact-application:{digest}"
        application_content_hash = canonical_live_page_content_runtime_hash(
            {
                "artifact_ref": artifact_ref,
                "artifact_content_hash": write.proposal_hash,
                "application_ref": application_ref,
                "journey_ref": write.run_input.journey_ref,
                "journey_version": write.run_input.journey_version,
            }
        )
        receipt = LandingProposalApplicationReceiptV1(
            organization_id=write.run_input.organization_id,
            team_run_id=write.run_input.team_run_id,
            work_item_ref=write.run_input.work_item_ref,
            journey_ref=write.run_input.journey_ref,
            journey_version=write.run_input.journey_version,
            proposal_ref=write.proposal.proposal_ref,
            proposal_hash=write.proposal_hash,
            artifact_ref=artifact_ref,
            artifact_content_hash=write.proposal_hash,
            application_ref=application_ref,
            application_content_hash=application_content_hash,
            target_version=write.run_input.journey_version,
            created=True,
        )
        self._applications[write.idempotency_key] = (write, receipt)
        return receipt

    async def materialize_live_page_content(
        self,
        request: LivePageContentMaterializationRequestV1,
    ) -> LivePageContentMaterializationReceiptV1:
        self.materialization_requests.append(request)
        existing = self._pages.get(request.idempotency_key)
        if existing is not None:
            if existing[0] != request:
                raise RuntimeError("page materialization idempotency key was reused with drift")
            return existing[1]

        digest = hashlib.sha256(
            f"{request.application_ref}:{request.logical_operation_ref}".encode()
        ).hexdigest()[:32]
        page_ref = f"growth-page:{digest}"
        page_content_hash = canonical_live_page_content_runtime_hash(
            {
                "page_ref": page_ref,
                "proposal_hash": request.proposal_hash,
                "application_content_hash": request.application_content_hash,
                "template_version": request.template_version,
                "expires_at": request.expires_at.isoformat(),
            }
        )
        receipt = LivePageContentMaterializationReceiptV1(
            organization_id=request.run_input.organization_id,
            team_run_id=request.run_input.team_run_id,
            journey_ref=request.run_input.journey_ref,
            journey_version=request.run_input.journey_version,
            proposal_hash=request.proposal_hash,
            application_ref=request.application_ref,
            application_content_hash=request.application_content_hash,
            page_ref=page_ref,
            page_version=1,
            page_content_hash=page_content_hash,
            expires_at=request.expires_at,
            created=True,
            provider_call_count=3,
            external_write_count=1,
        )
        self._pages[request.idempotency_key] = (request, receipt)
        return receipt

    async def finalize_live_page_content_run(
        self,
        request: LivePageContentFinalizeRequestV1,
    ) -> LivePageContentFinalizeReceiptV1:
        self.finalization_calls.append(request)
        existing = self._finalized.get(request.idempotency_key)
        if existing is not None:
            if existing[0] != request:
                raise RuntimeError("page-content finalization replay drifted")
            return existing[1]
        result = request.result
        receipt = LivePageContentFinalizeReceiptV1(
            organization_id=result.run_input.organization_id,
            team_run_id=result.run_input.team_run_id,
            result_hash=request.result_hash,
            created=True,
            provider_call_count=result.provider_call_count,
            external_write_count=result.external_write_count,
        )
        self._finalized[request.idempotency_key] = (request, receipt)
        return receipt

    async def fail_live_page_content_run(
        self,
        request: LivePageContentFailureRequestV1,
    ) -> LivePageContentFailureReceiptV1:
        self.failure_calls.append(request)
        existing = self._failures.get(request.idempotency_key)
        if existing is not None:
            if existing[0] != request:
                raise RuntimeError("page-content failure idempotency key was reused with drift")
            return existing[1].model_copy(update={"created": False})
        receipt = LivePageContentFailureReceiptV1(
            organization_id=request.run_input.organization_id,
            team_run_id=request.run_input.team_run_id,
            stage=request.stage,
            error_code=request.error_code,
            failure_hash=request.failure_hash,
            created=True,
            provider_call_count=0,
            external_write_count=0,
        )
        self._failures[request.idempotency_key] = (request, receipt)
        return receipt


__all__ = [
    "InMemoryLivePageContentRuntimePortV1",
    "LivePageContentRuntimeActivitiesV1",
    "LivePageContentRuntimePortV1",
]
