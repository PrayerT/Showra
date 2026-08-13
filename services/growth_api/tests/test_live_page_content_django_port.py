from __future__ import annotations

from uuid import uuid4

import pytest

from growth_runtime.live_page_content_agents import (
    materialize_landing_semantic_proposal_v1,
)
from growth_runtime.live_page_content_contracts import (
    LandingSemanticDecisionV1,
    ProductCapacityStatusV1,
    canonical_live_page_content_hash,
)
from growth_runtime.live_page_content_django_port import (
    LivePageContentDjangoPortError,
    load_content_research_input,
    persist_and_apply_landing_proposal,
    prepare_live_page_content_run,
)
from growth_runtime.live_page_content_runtime_contracts import (
    LandingProposalWriteV1,
    LivePageContentModelUsageV1,
)
from journeys.models import EvidenceObject, GateOutcome, GateResult, PersonalizedPageVersion
from team_runtime.models import (
    AgentArtifact,
    AgentRole,
    ArtifactApplication,
    TeamRun,
    TeamWorkItem,
)
from tests.test_live_page_only_materialization import (
    _attach_current_mandate_scope_evidence,
    _real_eligible_subject,
)

pytestmark = pytest.mark.django_db


def _write(subject: dict[str, object]) -> tuple[object, LandingProposalWriteV1]:
    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    research_input = load_content_research_input(preparation.run_input)
    decision = LandingSemanticDecisionV1(
        selected_claim_ordinals=tuple(item.ordinal for item in research_input.approved_claims),
        page_emphasis=research_input.allowed_page_emphases[0],
        cta_intent=research_input.allowed_cta_intents[0],
        unknown_disclosure=research_input.allowed_unknown_disclosures[0],
    )
    proposal = materialize_landing_semantic_proposal_v1(research_input, decision)
    write = LandingProposalWriteV1(
        run_input=preparation.run_input,
        proposal=proposal,
        proposal_hash=canonical_live_page_content_hash(proposal),
        model_usage=LivePageContentModelUsageV1(
            input_tokens=100,
            output_tokens=20,
            total_tokens=120,
        ),
        idempotency_key=f"landing-proposal-{uuid4().hex}",
    )
    return research_input, write


def test_prepare_is_stable_and_creates_only_one_content_work_item() -> None:
    subject = _real_eligible_subject("content-prepare")

    first = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    replay = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )

    assert first.created is True
    assert replay.created is False
    assert replay.run_input == first.run_input
    run = TeamRun.objects.get(child_workflow_id=first.run_input.workflow_id)
    work_items = list(TeamWorkItem.objects.filter(team_run=run))
    assert len(work_items) == 1
    assert work_items[0].assigned_role == AgentRole.CONTENT_SPECIALIST


def test_load_projects_pinned_truth_with_epistemic_columns_and_outbound_claims() -> None:
    subject = _real_eligible_subject("content-projection")
    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )

    projected = load_content_research_input(preparation.run_input)
    replay = load_content_research_input(preparation.run_input)

    assert replay == projected
    assert projected.verified_account_facts
    assert projected.verified_application_facts or projected.supported_application_inferences
    assert projected.technical_constraint_facts
    assert "COMMERCIAL_CONSTRAINTS_KNOWN" in projected.commercial_constraint_codes
    assert projected.capacity_status == ProductCapacityStatusV1.VERIFIED_AVAILABLE
    assert projected.certification_facts
    assert projected.allowed_cta_capability_codes
    assert not set(projected.verified_product_facts).intersection(
        projected.supported_product_inferences
    )
    assert all(item.claim_ref for item in projected.approved_claims)
    catalog_claims = {
        item["claim_id"]: item
        for item in subject["product"].approved_claims
        if item["approval_scope"] == "OUTBOUND"
    }
    assert set(item.claim_ref for item in projected.approved_claims).issubset(catalog_claims)
    assert projected.product_snapshot_ref == f"product-snapshot:{subject['product'].id}"


def test_content_projection_accepts_only_the_exact_current_mandate_scope_row() -> None:
    subject = _real_eligible_subject("content-current-mandate-authority")
    authority = _attach_current_mandate_scope_evidence(subject)

    preparation = prepare_live_page_content_run(
        subject["organization"].id,
        subject["journey"].id,
    )
    projected = load_content_research_input(preparation.run_input)

    assert authority.evidence_ref in projected.account_evidence_refs
    assert PersonalizedPageVersion.objects.filter(journey=subject["journey"]).count() == 0


@pytest.mark.parametrize("gate_code", ("APPLICATION_TECHNICAL_FIT", "REGION"))
def test_content_projection_rejects_mandate_authority_without_gate_facts(
    gate_code: str,
) -> None:
    subject = _real_eligible_subject(f"content-mandate-cross-gate-{gate_code.lower()}")
    authority = _attach_current_mandate_scope_evidence(subject)
    gate = GateResult.objects.get(
        journey=subject["journey"],
        gate_code=gate_code,
    )
    GateResult.objects.filter(id=gate.id).update(evidence_refs=[authority.evidence_ref])

    with pytest.raises(LivePageContentDjangoPortError) as captured:
        prepare_live_page_content_run(
            subject["organization"].id,
            subject["journey"].id,
        )

    assert captured.value.reason_code == "LIVE_PAGE_CONTENT_EVIDENCE_INVALID"


@pytest.mark.parametrize("tamper", ("ordinary_internal", "mandate_hash"))
def test_content_projection_rejects_broadened_or_drifted_control_authority(
    tamper: str,
) -> None:
    subject = _real_eligible_subject(f"content-control-authority-{tamper}")
    if tamper == "ordinary_internal":
        EvidenceObject.objects.filter(journey=subject["journey"]).update(
            legal_basis="INTERNAL_CONTROL_PLANE"
        )
    else:
        authority = _attach_current_mandate_scope_evidence(subject)
        EvidenceObject.objects.filter(id=authority.id).update(content_hash=f"sha256:{'f' * 64}")

    with pytest.raises(LivePageContentDjangoPortError) as captured:
        prepare_live_page_content_run(
            subject["organization"].id,
            subject["journey"].id,
        )

    assert captured.value.reason_code == "LIVE_PAGE_CONTENT_EVIDENCE_INVALID"


def test_persist_and_apply_is_idempotent_and_remains_proposal_only() -> None:
    subject = _real_eligible_subject("content-proposal")
    _research_input, write = _write(subject)

    first = persist_and_apply_landing_proposal(write)
    replay = persist_and_apply_landing_proposal(write)

    assert first.created is True
    assert replay.created is False
    assert replay.model_copy(update={"created": True}) == first
    assert first.target_entity_type == "ProspectJourney"
    assert first.target_version == subject["journey"].version
    assert AgentArtifact.objects.count() >= 1
    assert (
        ArtifactApplication.objects.filter(
            target_entity_type="ProspectJourney",
            target_entity_id=subject["journey"].id,
            target_version=subject["journey"].version,
        ).count()
        == 1
    )
    assert PersonalizedPageVersion.objects.filter(journey=subject["journey"]).count() == 0


def test_prepare_fails_closed_when_one_standard_gate_is_not_passed() -> None:
    subject = _real_eligible_subject("content-gate-block")
    gate = GateResult.objects.filter(journey=subject["journey"]).order_by("id").first()
    assert gate is not None
    GateResult.objects.filter(id=gate.id).update(outcome=GateOutcome.FAIL)

    with pytest.raises(LivePageContentDjangoPortError) as captured:
        prepare_live_page_content_run(
            subject["organization"].id,
            subject["journey"].id,
        )

    assert captured.value.reason_code == "LIVE_PAGE_CONTENT_ACCOUNT_GATES_INVALID"
