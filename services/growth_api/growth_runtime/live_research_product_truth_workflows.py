"""One-Activity child Workflow for replayable LIVE product-truth preparation."""

from __future__ import annotations

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy, VersioningBehavior
from temporalio.exceptions import ApplicationError

from .live_research_product_truth_contracts import (
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthRunInputV1,
)
from .live_research_product_truth_names import (
    LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1,
    MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1,
)

NON_RETRYABLE_PRODUCT_TRUTH_ACTIVITY_ERRORS_V1 = (
    "LIVE_PRODUCT_TRUTH_REF_INVALID",
    "LIVE_PRODUCT_TRUTH_MANDATE_REF_INVALID",
    "LIVE_PRODUCT_TRUTH_SCOPE_NOT_FOUND",
    "LIVE_PRODUCT_TRUTH_FROZEN_SCOPE_DRIFTED",
    "LIVE_PRODUCT_TRUTH_OPERATOR_UNAVAILABLE",
    "LIVE_PRODUCT_TRUTH_OPERATOR_UNAUTHORIZED",
    "LIVE_PRODUCT_TRUTH_RECEIPT_GRAPH_MISSING",
    "LIVE_PRODUCT_TRUTH_NOT_LATEST_MATERIALIZATION",
    "LIVE_PRODUCT_TRUTH_RECEIPT_LINEAGE_DRIFTED",
    "LIVE_PRODUCT_TRUTH_STATUS_COUNTS_DRIFTED",
    "LIVE_PRODUCT_TRUTH_CATALOG_ACCOUNTING_INVALID",
    "LIVE_PRODUCT_TRUTH_SERVICE_REPLAY_DRIFTED",
    "LIVE_PRODUCT_TRUTH_CATALOG_CLIENT_NOT_CLOSABLE",
    "LIVE_PRODUCT_TRUTH_ACTIVITY_RECEIPT_DRIFTED",
    "LIVE_OPERATIONAL_OPERATOR_REQUIRED",
    "LIVE_OPERATIONAL_SCOPE_INVALID",
    "LIVE_OPERATIONAL_IDEMPOTENCY_CONFLICT",
    "LIVE_OPERATIONAL_INTEGRITY_ERROR",
)


@workflow.defn(
    name=LIVE_RESEARCH_PRODUCT_TRUTH_WORKFLOW_V1,
    versioning_behavior=VersioningBehavior.PINNED,
)
class LiveResearchProductTruthWorkflowV1:
    """Prepare current Catalog truth; never call an Agent or customer provider."""

    @workflow.run
    async def run(
        self,
        run_input: LiveResearchProductTruthRunInputV1,
    ) -> LiveResearchProductTruthReceiptV1:
        self._assert_input_boundary(run_input)
        receipt = await workflow.execute_activity(
            MATERIALIZE_LIVE_RESEARCH_PRODUCT_TRUTH_ACTIVITY_V1,
            run_input,
            result_type=LiveResearchProductTruthReceiptV1,
            schedule_to_close_timeout=timedelta(minutes=15),
            start_to_close_timeout=timedelta(minutes=12),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(seconds=1),
                backoff_coefficient=2.0,
                maximum_interval=timedelta(seconds=20),
                maximum_attempts=run_input.activity_attempts,
                non_retryable_error_types=list(NON_RETRYABLE_PRODUCT_TRUTH_ACTIVITY_ERRORS_V1),
            ),
        )
        self._assert_receipt_boundary(run_input, receipt)
        return receipt

    @staticmethod
    def _assert_input_boundary(run_input: LiveResearchProductTruthRunInputV1) -> None:
        if (
            run_input.execution_mode != "LIVE"
            or run_input.execution_profile != "LIVE_SHADOW"
            or run_input.customer_side_effects_enabled
            or run_input.activity_attempts != 3
        ):
            raise ApplicationError(
                "product-truth child input crossed the LIVE_SHADOW read-only fence",
                type="LiveResearchProductTruthInputBoundaryViolated",
                non_retryable=True,
            )

    @staticmethod
    def _assert_receipt_boundary(
        run_input: LiveResearchProductTruthRunInputV1,
        receipt: LiveResearchProductTruthReceiptV1,
    ) -> None:
        if (
            receipt.organization_id != run_input.organization_id
            or receipt.team_id != run_input.team_id
            or receipt.runtime_binding_id != run_input.runtime_binding_id
            or receipt.requesting_team_run_ref != run_input.requesting_team_run_ref
            or receipt.activation_epoch != run_input.activation_epoch
            or receipt.binding_generation != run_input.binding_generation
            or receipt.mandate_ref != run_input.mandate_ref
            or receipt.mandate_version != run_input.mandate_version
            or receipt.mandate_content_hash != run_input.mandate_content_hash
            or (
                run_input.authorized_operator_ref is None
                and receipt.operator_authorization != "MANDATE_ACTIVATOR"
            )
            or (
                run_input.authorized_operator_ref is not None
                and (
                    receipt.effective_operator_ref != run_input.authorized_operator_ref
                    or receipt.operator_authorization != "AUTHORIZED_OPERATOR"
                )
            )
            or receipt.customer_side_effect_count != 0
            or receipt.search_provider_call_count != 0
            or receipt.source_fetch_count != 0
            or receipt.page_publish_count != 0
            or receipt.provider_send_count != 0
            or receipt.external_write_count != 0
        ):
            raise ApplicationError(
                "product-truth Activity receipt crossed its immutable scope",
                type="LiveResearchProductTruthReceiptBoundaryViolated",
                non_retryable=True,
            )


__all__ = [
    "LiveResearchProductTruthWorkflowV1",
    "NON_RETRYABLE_PRODUCT_TRUTH_ACTIVITY_ERRORS_V1",
]
