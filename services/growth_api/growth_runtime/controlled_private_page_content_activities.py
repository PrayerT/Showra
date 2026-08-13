"""Narrow Temporal Activities for the PageCase ContentSpecialist lane."""

from __future__ import annotations

from typing import Protocol

from temporalio import activity
from temporalio.exceptions import ApplicationError

from .controlled_private_page_content_contracts import (
    ControlledPrivatePageContentFailureReceiptV1,
    ControlledPrivatePageContentFailureRequestV1,
    ControlledPrivatePageContentInputV1,
    ControlledPrivatePageContentRunInputV1,
    ControlledPrivatePageMaterializationReceiptV1,
    ControlledPrivatePageMaterializationRequestV1,
    ControlledPrivatePageProposalReceiptV1,
    ControlledPrivatePageProposalWriteV1,
)
from .controlled_private_page_content_names import (
    FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1,
    LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1,
    MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1,
    PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1,
)


class ControlledPrivatePageContentRuntimePortV1(Protocol):
    async def load_controlled_private_page_content_input(
        self,
        run_input: ControlledPrivatePageContentRunInputV1,
    ) -> ControlledPrivatePageContentInputV1: ...

    async def persist_controlled_private_page_content_plan(
        self,
        write: ControlledPrivatePageProposalWriteV1,
    ) -> ControlledPrivatePageProposalReceiptV1: ...

    async def materialize_controlled_private_page(
        self,
        request: ControlledPrivatePageMaterializationRequestV1,
    ) -> ControlledPrivatePageMaterializationReceiptV1: ...

    async def fail_controlled_private_page_content_run(
        self,
        request: ControlledPrivatePageContentFailureRequestV1,
    ) -> ControlledPrivatePageContentFailureReceiptV1: ...


class ControlledPrivatePageContentActivitiesV1:
    def __init__(self, port: ControlledPrivatePageContentRuntimePortV1) -> None:
        self._port = port

    @activity.defn(name=LOAD_CONTROLLED_PRIVATE_PAGE_CONTENT_INPUT_ACTIVITY_V1)
    async def load_input(
        self,
        run_input: ControlledPrivatePageContentRunInputV1,
    ) -> ControlledPrivatePageContentInputV1:
        result = await self._port.load_controlled_private_page_content_input(run_input)
        if (
            result.page_case_ref != run_input.page_case_ref
            or result.page_case_content_hash != run_input.page_case_content_hash
            or result.qualification_projection_hash != run_input.qualification_projection_hash
            or result.product_snapshot_hash != run_input.product_snapshot_hash
            or result.delivery_authorization != "NONE"
            or result.buyer_label_authorization != "NONE"
            or result.interaction_authorization != "NONE"
            or result.public_access
        ):
            raise ApplicationError(
                "PageCase content input crossed its frozen zero-effect scope",
                type="ControlledPrivatePageContentInputBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=PERSIST_CONTROLLED_PRIVATE_PAGE_CONTENT_PLAN_ACTIVITY_V1)
    async def persist_plan(
        self,
        write: ControlledPrivatePageProposalWriteV1,
    ) -> ControlledPrivatePageProposalReceiptV1:
        result = await self._port.persist_controlled_private_page_content_plan(write)
        if (
            result.organization_id != write.run_input.organization_id
            or result.team_run_id != write.run_input.team_run_id
            or result.page_case_ref != write.run_input.page_case_ref
            or result.proposal_hash != write.proposal_hash
            or result.artifact_content_hash != write.proposal_hash
            or result.status != "ACCEPTED_PLAN_RECORDED"
            or result.page_provider_call_count != 0
            or result.provider_send_count != 0
            or result.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "durable PageCase plan receipt crossed its write",
                type="ControlledPrivatePageContentPlanBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=MATERIALIZE_CONTROLLED_PRIVATE_PAGE_ACTIVITY_V1)
    async def materialize_page(
        self,
        request: ControlledPrivatePageMaterializationRequestV1,
    ) -> ControlledPrivatePageMaterializationReceiptV1:
        result = await self._port.materialize_controlled_private_page(request)
        if (
            result.organization_id != request.run_input.organization_id
            or result.team_run_id != request.run_input.team_run_id
            or result.page_case_ref != request.run_input.page_case_ref
            or result.plan_artifact_ref != request.plan_receipt.artifact_ref
            or result.plan_application_ref != request.plan_receipt.application_ref
            or result.status != "READY"
            or result.public_access
            or result.delivery_authorization != "NONE"
            or result.buyer_label_authorization != "NONE"
            or result.interaction_authorization != "NONE"
            or result.provider_call_count > 3
            or result.provider_send_count != 0
            or result.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "PageCase materialization receipt crossed its accepted plan",
                type="ControlledPrivatePageMaterializationBoundaryViolated",
                non_retryable=True,
            )
        return result

    @activity.defn(name=FAIL_CONTROLLED_PRIVATE_PAGE_CONTENT_RUN_ACTIVITY_V1)
    async def fail_run(
        self,
        request: ControlledPrivatePageContentFailureRequestV1,
    ) -> ControlledPrivatePageContentFailureReceiptV1:
        result = await self._port.fail_controlled_private_page_content_run(request)
        if (
            result.organization_id != request.run_input.organization_id
            or result.team_run_id != request.run_input.team_run_id
            or result.page_case_ref != request.run_input.page_case_ref
            or result.error_code != request.error_code
            or result.provider_send_count != 0
            or result.customer_side_effect_count != 0
        ):
            raise ApplicationError(
                "PageCase failure receipt crossed its run",
                type="ControlledPrivatePageContentFailureBoundaryViolated",
                non_retryable=True,
            )
        return result

    @property
    def registered_activities(self) -> tuple[object, ...]:
        return (self.load_input, self.persist_plan, self.materialize_page, self.fail_run)


__all__ = [
    "ControlledPrivatePageContentActivitiesV1",
    "ControlledPrivatePageContentRuntimePortV1",
]
