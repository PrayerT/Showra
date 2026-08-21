from __future__ import annotations

import pytest

from growth_runtime.live_research_product_truth_contracts import (
    LiveResearchCatalogCallCountsV1,
    LiveResearchProductTruthAssessmentReceiptV1,
    LiveResearchProductTruthExcludedCountsV1,
    LiveResearchProductTruthReceiptV1,
    LiveResearchProductTruthStatusCountsV1,
)
from growth_runtime.live_research_team_contracts import (
    LIVE_RESEARCH_TEAM_ROLE_ORDER_V1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRunInputV1,
    _assert_product_truth_receipt_consistent,
)


def _run_input() -> LiveResearchTeamRunInputV1:
    return LiveResearchTeamRunInputV1(
        organization_id="organization:t",
        team_id="company-growth-team:t",
        runtime_binding_id="runtime-binding:t",
        team_run_id="team-run:t",
        activation_epoch=2,
        binding_generation=4,
        mandate_ref="growth-mandate:t",
        mandate_version=6,
        mandate_content_hash="a" * 64,
        subject_ref="portfolio-snapshot:t",
        subject_content_hash="b" * 64,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:{role.value.lower()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def _receipt(run_input: LiveResearchTeamRunInputV1) -> LiveResearchProductTruthReceiptV1:
    return LiveResearchProductTruthReceiptV1(
        organization_id=run_input.organization_id,
        team_id=run_input.team_id,
        runtime_binding_id=run_input.runtime_binding_id,
        requesting_team_run_ref=run_input.team_run_id,
        activation_epoch=run_input.activation_epoch,
        binding_generation=run_input.binding_generation,
        mandate_ref=run_input.mandate_ref,
        mandate_version=run_input.mandate_version,
        mandate_content_hash=run_input.mandate_content_hash,
        official_public_document_fetch_authority=None,
        official_public_document_fetch_authority_hash=None,
        official_research_cycle_authority=None,
        official_research_cycle_authority_hash=None,
        effective_operator_ref="user:mandate-activator",
        operator_authorization="MANDATE_ACTIVATOR",
        materialization_team_run_ref="team-run:materialization:t",
        portfolio_snapshot_ref="portfolio-snapshot:t",
        portfolio_snapshot_hash="sha256:" + ("c" * 64),
        assessments=(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref="product-promotion-assessment:t",
                content_hash="sha256:" + ("d" * 64),
                status="READY",
            ),
        ),
        status_counts=LiveResearchProductTruthStatusCountsV1(
            ready=1,
            not_ready=0,
            review_required=0,
        ),
        excluded_counts=LiveResearchProductTruthExcludedCountsV1(
            not_ready=0,
            review_required=0,
        ),
        ready_product_count=1,
        catalog_product_count=1,
        catalog_calls=LiveResearchCatalogCallCountsV1(
            fetch_portfolio_page=0,
            fetch_product_snapshot=0,
            fetch_product_evidence=0,
            fetch_product_event_page=0,
            total=0,
        ),
        portfolio_admitted=True,
        reason_codes=("LIVE_PRODUCT_TRUTH_READY",),
    )


def test_model_copy_sets_receipt_without_full_revalidation() -> None:
    run_input = _run_input()
    receipt = _receipt(run_input)

    active = run_input.model_copy(update={"product_truth_receipt": receipt})

    assert active.product_truth_receipt is receipt
    _assert_product_truth_receipt_consistent(active)


def test_receipt_consistency_guard_still_rejects_drifted_team_run() -> None:
    run_input = _run_input()
    drifted = _receipt(run_input).model_copy(
        update={"requesting_team_run_ref": "team-run:other"}
    )
    active = run_input.model_copy(update={"product_truth_receipt": drifted})

    with pytest.raises(ValueError, match="immutable fence"):
        _assert_product_truth_receipt_consistent(active)
