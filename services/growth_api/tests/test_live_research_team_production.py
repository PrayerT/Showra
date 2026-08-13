from __future__ import annotations

from uuid import uuid4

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
    LiveResearchRoleDispositionV1,
    LiveResearchRoleWorkItemRefV1,
    LiveResearchTeamRoleV1,
    LiveResearchTeamRunInputV1,
)
from growth_runtime.live_research_team_django_port import (
    LiveResearchTeamPersistenceConflict,
)
from growth_runtime.live_research_team_production import (
    DeterministicLiveResearchAdmissionPolicyV1,
    DjangoMandateLiveResearchSubjectResolverV1,
)


def _run_input() -> LiveResearchTeamRunInputV1:
    mandate_id = uuid4()
    organization_id = f"organization:{uuid4()}"
    team_id = f"company-growth-team:{uuid4()}"
    runtime_binding_id = f"runtime-binding:{uuid4()}"
    team_run_id = f"team-run:{uuid4()}"
    mandate_ref = f"growth-mandate:{mandate_id}:v3"
    product_truth = LiveResearchProductTruthReceiptV1(
        organization_id=organization_id,
        team_id=team_id,
        runtime_binding_id=runtime_binding_id,
        requesting_team_run_ref=team_run_id,
        activation_epoch=2,
        binding_generation=1,
        mandate_ref=mandate_ref,
        mandate_version=3,
        mandate_content_hash="a" * 64,
        effective_operator_ref=f"user:{uuid4()}",
        operator_authorization="MANDATE_ACTIVATOR",
        materialization_team_run_ref=f"team-run:{uuid4()}",
        portfolio_snapshot_ref=f"portfolio-snapshot:{uuid4()}",
        portfolio_snapshot_hash="sha256:" + ("b" * 64),
        assessments=(
            LiveResearchProductTruthAssessmentReceiptV1(
                assessment_ref=f"product-promotion-assessment:{uuid4()}",
                content_hash="sha256:" + ("c" * 64),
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
    return LiveResearchTeamRunInputV1(
        organization_id=organization_id,
        team_id=team_id,
        runtime_binding_id=runtime_binding_id,
        team_run_id=team_run_id,
        activation_epoch=2,
        binding_generation=1,
        mandate_ref=mandate_ref,
        mandate_version=3,
        mandate_content_hash="a" * 64,
        subject_ref=mandate_ref,
        subject_content_hash="a" * 64,
        product_truth_receipt=product_truth,
        role_work_items=tuple(
            LiveResearchRoleWorkItemRefV1(
                role=role,
                work_item_ref=f"team-work-item:{uuid4()}",
            )
            for role in LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
        ),
    )


def test_production_subject_and_admission_keep_all_nine_roles_visible() -> None:
    run_input = _run_input()
    subject = DjangoMandateLiveResearchSubjectResolverV1().resolve(run_input)
    admission = DeterministicLiveResearchAdmissionPolicyV1().admit(run_input, subject)

    assert subject.subject_type == "GROWTH_MANDATE"
    assert admission.admitted is True
    assert tuple(item.role for item in admission.role_directives) == (
        LIVE_RESEARCH_TEAM_ROLE_ORDER_V1
    )
    dispositions = {item.role: item.disposition for item in admission.role_directives}
    assert dispositions[LiveResearchTeamRoleV1.SOURCE_VERIFIER] == (
        LiveResearchRoleDispositionV1.RUN
    )
    assert dispositions[LiveResearchTeamRoleV1.CONTENT_SPECIALIST] == (
        LiveResearchRoleDispositionV1.DEFER
    )
    assert dispositions[LiveResearchTeamRoleV1.ENGAGEMENT_AGENT] == (
        LiveResearchRoleDispositionV1.DEFER
    )


def test_production_subject_rejects_server_selected_non_mandate_subject() -> None:
    run_input = _run_input().model_copy(
        update={
            "subject_ref": f"product-market-hypothesis:{uuid4()}:v1",
        }
    )
    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_MANDATE_REF_INVALID",
    ):
        DjangoMandateLiveResearchSubjectResolverV1().resolve(run_input)


def test_production_admission_blocks_all_roles_when_product_truth_has_zero_ready() -> None:
    ready_input = _run_input()
    assert ready_input.product_truth_receipt is not None
    ready_receipt = ready_input.product_truth_receipt
    assessment = ready_receipt.assessments[0].model_copy(update={"status": "NOT_READY"})
    blocked_receipt = LiveResearchProductTruthReceiptV1.model_validate(
        {
            **ready_receipt.model_dump(mode="json"),
            "assessments": [assessment.model_dump(mode="json")],
            "status_counts": {
                "ready": 0,
                "not_ready": 1,
                "review_required": 0,
            },
            "excluded_counts": {
                "mandate_excluded": 0,
                "not_ready": 1,
                "review_required": 0,
            },
            "ready_product_count": 0,
            "portfolio_admitted": False,
            "reason_codes": ["LIVE_PRODUCT_TRUTH_ZERO_READY"],
        }
    )
    run_input = LiveResearchTeamRunInputV1.model_validate(
        {
            **ready_input.model_dump(mode="json"),
            "product_truth_receipt": blocked_receipt.model_dump(mode="json"),
        }
    )
    subject = DjangoMandateLiveResearchSubjectResolverV1().resolve(run_input)

    admission = DeterministicLiveResearchAdmissionPolicyV1().admit(run_input, subject)

    assert admission.admitted is False
    assert all(
        directive.disposition == LiveResearchRoleDispositionV1.BLOCK
        for directive in admission.role_directives
    )
    assert admission.reason_codes == ("LIVE_PRODUCT_TRUTH_ZERO_READY",)


def test_production_admission_rejects_missing_product_truth_receipt() -> None:
    run_input = _run_input().model_copy(update={"product_truth_receipt": None})
    subject = DjangoMandateLiveResearchSubjectResolverV1().resolve(run_input)

    with pytest.raises(
        LiveResearchTeamPersistenceConflict,
        match="LIVE_RESEARCH_PRODUCT_TRUTH_RECEIPT_REQUIRED",
    ):
        DeterministicLiveResearchAdmissionPolicyV1().admit(run_input, subject)
